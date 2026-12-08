import java.io.*;
import java.lang.reflect.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;

/** Independent calls inside one JVM; no target algorithm or source is changed. */
public final class ObserveBatch {
    private static final String PREFIX = "FSF_OBSERVER_V1";
    private static final String GUARD = "DYNAMIC_SLICE_UNOBSERVED_BRANCH";
    private static final PrintStream OUT = System.out;
    private static final PrintStream SINK = new PrintStream(new OutputStream() {
        public void write(int b) {}
        public void write(byte[] b, int off, int len) {}
    });

    private static String b64(String s) {
        return Base64.getEncoder().encodeToString(s.getBytes(StandardCharsets.UTF_8));
    }
    private static Class<?> type(String name) {
        if (name.equals("int")) return int.class;
        if (name.equals("boolean")) return boolean.class;
        if (name.equals("double")) return double.class;
        if (name.equals("char")) return char.class;
        throw new IllegalArgumentException("Unsupported parameter type: " + name);
    }
    private static Object parse(String token, String name) {
        if (name.equals("int")) return Integer.valueOf(token);
        if (name.equals("boolean")) {
            if (!token.equals("true") && !token.equals("false"))
                throw new IllegalArgumentException("Invalid boolean token");
            return Boolean.valueOf(token);
        }
        if (name.equals("double")) return Double.valueOf(token);
        if (name.equals("char")) {
            int code = Integer.parseInt(token);
            if (code < 0 || code > 65535) throw new IllegalArgumentException("Invalid char code");
            return Character.valueOf((char) code);
        }
        throw new IllegalArgumentException("Unsupported parameter type: " + name);
    }
    private static String value(Object obj, Class<?> declared) {
        if (declared == void.class) return "void";
        if (obj == null) return "null";
        if (obj instanceof Double) {
            double v = ((Double) obj).doubleValue();
            return Double.toHexString(v) + "|bits=" + Long.toHexString(Double.doubleToRawLongBits(v));
        }
        if (obj instanceof Float) {
            float v = ((Float) obj).floatValue();
            return Float.toHexString(v) + "|bits=" + Integer.toHexString(Float.floatToRawIntBits(v));
        }
        if (obj instanceof Character) return Integer.toString(((Character) obj).charValue());
        if (obj instanceof String) return "base64:" + b64((String) obj);
        if (obj instanceof Number || obj instanceof Boolean) return obj.toString();
        throw new IllegalArgumentException("Unsupported return object: " + obj.getClass().getName());
    }
    private static boolean isGuard(Throwable t) {
        Set<Throwable> seen = Collections.newSetFromMap(new IdentityHashMap<Throwable, Boolean>());
        while (t != null && seen.add(t)) {
            if (t.getClass().getName().contains(GUARD) ||
                    (t.getMessage() != null && t.getMessage().contains(GUARD))) return true;
            t = t.getCause();
        }
        return false;
    }
    private static void record(int index, String kind, String declared, String encoded, String message) {
        OUT.println(PREFIX + "\tRESULT\t" + index + "\t" + kind + "\t" +
                b64(declared) + "\t" + b64(encoded) + "\t" + b64(message));
        OUT.flush();
    }
    public static void main(String[] args) throws Exception {
        if (args.length != 5) throw new IllegalArgumentException(
                "classes-dir class-name method-name parameter-types input-tsv");
        URL target = new File(args[0]).toURI().toURL();
        String[] names = args[3].isEmpty() ? new String[0] : args[3].split(",");
        Class<?>[] types = new Class<?>[names.length];
        for (int i = 0; i < names.length; i++) types[i] = type(names[i]);
        List<String> inputs = Files.readAllLines(Paths.get(args[4]), StandardCharsets.UTF_8);
        // Target printing is outside the observation contract and cannot corrupt the protocol.
        System.setOut(SINK);
        System.setErr(SINK);
        for (int index = 0; index < inputs.size(); index++) {
            OUT.println(PREFIX + "\tSTART\t" + index);
            OUT.flush();
            String[] tokens = names.length == 0 ? new String[0] : inputs.get(index).split("\t", -1);
            try (URLClassLoader loader = new URLClassLoader(new URL[] {target}, null)) {
                if (tokens.length != names.length) throw new IllegalArgumentException("Argument count differs");
                Object[] actual = new Object[names.length];
                for (int i = 0; i < names.length; i++) actual[i] = parse(tokens[i], names[i]);
                // Fresh application classes reset static state for each independent input.
                Class<?> cls = Class.forName(args[1], false, loader);
                Method method = cls.getDeclaredMethod(args[2], types);
                method.setAccessible(true);
                Object instance = null;
                if (!Modifier.isStatic(method.getModifiers())) {
                    Constructor<?> ctor = cls.getDeclaredConstructor();
                    ctor.setAccessible(true);
                    instance = ctor.newInstance();
                }
                try {
                    Object returned = method.invoke(instance, actual);
                    record(index, "value", method.getReturnType().getName(),
                            value(returned, method.getReturnType()), "");
                } catch (InvocationTargetException wrapped) {
                    Throwable targetException = wrapped.getTargetException();
                    record(index, isGuard(targetException) ? "unobserved_branch" : "exception",
                            targetException.getClass().getName(), "",
                            String.valueOf(targetException.getMessage()));
                }
            } catch (Throwable harnessError) {
                record(index, "observer_error", harnessError.getClass().getName(), "",
                        String.valueOf(harnessError.getMessage()));
            }
        }
        OUT.println(PREFIX + "\tDONE\t" + inputs.size());
        OUT.flush();
    }
}
