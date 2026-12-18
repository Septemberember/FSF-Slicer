import java.io.*;
import java.lang.classfile.*;
import java.lang.classfile.instruction.LineNumber;
import java.lang.constant.*;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.*;

public final class RunJava {

    public interface Guard { boolean applies(Object[] input); }
    public interface Spec extends Guard {
        Object[] candidates(Object[] input);
        boolean allows(Object[] input, Object output);
        Object project(Object value, String exception);
    }
    public static final Object NO_RETURN = new Object();
    static final Set<String> KNOWN_EXCEPTIONS = Set.of("java.lang.ArithmeticException", "java.lang.NullPointerException",
            "java.lang.ArrayIndexOutOfBoundsException", "java.lang.IndexOutOfBoundsException",
            "java.lang.IllegalArgumentException", "java.lang.IllegalStateException", "java.lang.RuntimeException",
            "java.lang.NegativeArraySizeException", "java.lang.StringIndexOutOfBoundsException",
            "java.lang.NumberFormatException");
    static Object box(long n, Class<?> k) {
        if (k == int.class) return (int)n;
        if (k == boolean.class) return n != 0;
        if (k == long.class) return n;
        if (k == byte.class) return (byte)n;
        if (k == short.class) return (short)n;
        if (k == char.class) return (char)n;
        throw new IllegalArgumentException("Unsupported input " + k);
    }
    static String key(Object v) {
        if (v == null) return "n";
        if (v instanceof Double z) return "d" + HexFormat.of().toHexDigits(Double.doubleToLongBits(z));
        if (v instanceof Boolean b) return b ? "b1" : "b0";
        if (v instanceof Character c) return "i" + (int)c;
        if (v instanceof String s) {

            byte[] units = new byte[s.length()*2];
            for (int i=0;i<s.length();i++) {
                char c=s.charAt(i); units[2*i]=(byte)(c>>>8); units[2*i+1]=(byte)c;
            }
            return "s" + Base64.getEncoder().encodeToString(units);
        }
        if (v instanceof Number n) return "i" + n.longValue();
        throw new IllegalArgumentException("Unsupported observation " + v.getClass());
    }

    record Observation(Object value, String exception) {
        String wire() { return exception == null ? key(value) : "!" + exception; }
    }
    static Observation execute(Method method, Object[] input) throws Exception {
        try { return new Observation(method.invoke(null,input),null); }
        catch (InvocationTargetException problem) {
            Throwable cause = problem.getCause();
            String name = cause.getClass().getName();
            if (!KNOWN_EXCEPTIONS.contains(name)) throw new IOException("Unmodeled JVM outcome: " + name, cause);
            return new Observation(null,name);
        }
    }

    static final Map<String, Class<?>> TYPES = Map.of("byte", byte.class, "short", short.class,
        "char", char.class, "int", int.class, "long", long.class, "boolean", boolean.class, "double", double.class);

    static Object argument(Class<?> type, String value) {
        if (type == boolean.class) return Boolean.valueOf(value);
        if (type == byte.class) return Byte.valueOf(value);
        if (type == short.class) return Short.valueOf(value);
        if (type == char.class) return Character.valueOf((char) Integer.parseInt(value));
        if (type == long.class) return Long.valueOf(value);
        if (type == double.class) return Double.longBitsToDouble(Long.parseUnsignedLong(value, 16));
        if (type == int.class) return Integer.valueOf(value);
        throw new IllegalArgumentException("Unsupported JVM parameter: " + type);
    }

    private static long executeNs, setupNs;
    private static int count;
    private static long digest;
    private static final int[] lines=new int[128];

    public static void record(int line) {
        if (count<lines.length) lines[count]=line;
        digest=digest*1000003L+line;
        ++count;
    }

    static final class Isolated extends ClassLoader {
        Class<?> materialize(byte[] bytes) { return defineClass(null,bytes,0,bytes.length); }
    }

    static Method instrument(Method method) throws Exception {
        String path="/"+method.getDeclaringClass().getName().replace('.','/')+".class";
        byte[] data;
        try (InputStream in=RunJava.class.getResourceAsStream(path)) { data=in.readAllBytes(); }
        ClassFile api=ClassFile.of();
        ClassModel cls=api.parse(data);
        ClassDesc recorder=ClassDesc.of("RunJava");
        byte[] tracedBytes=api.transformClass(cls,ClassTransform.transformingMethodBodies(
            m->m.methodName().equalsString(method.getName()), (b,element)->{

                b.with(element);
                if (element instanceof LineNumber marker) {

                    b.ldc(marker.line()-1).invokestatic(recorder,"record",MethodTypeDesc.of(ConstantDescs.CD_void,ConstantDescs.CD_int));
                }
            }));
        Method traced=new Isolated().materialize(tracedBytes).getDeclaredMethod(method.getName(),method.getParameterTypes());
        traced.setAccessible(true);
        return traced;
    }

    static String recordPath(Method copy,Object[] input,Observation ordinary) throws Exception {
        count=0; digest=0;
        Observation observed=execute(copy,input);
        if (!observed.equals(ordinary)) throw new AssertionError("Instrumentation changed the JVM result");
        return count+"|"+Long.toUnsignedString(digest,16)+"|"+Arrays.toString(Arrays.copyOf(lines,Math.min(count,lines.length)));
    }

    static String show(Observation result) {
        if (result.exception()!=null) return "exception\t" + result.exception();
        Object v = result.value();
        if (v instanceof Double d) return "return\t" + HexFormat.of().toHexDigits(Double.doubleToLongBits(d));
        if (v instanceof Character c) v = (int)c.charValue();
        return "return\t" + String.valueOf(v);
    }

    static void grid(Method method, Spec spec, String[] args, PrintStream out) throws Exception {
        Class<?>[] types = method.getParameterTypes();
        int len=types.length;
        long[] lo=new long[len], width=new long[len];
        long n=1, admitted=0, bad=-1;
        for (int i=0; i<len; ++i) {
            lo[i]=Long.parseLong(args[4+2*i]);
            width[i]=Long.parseLong(args[5+2*i])-lo[i]+1;
            n=Math.multiplyExact(n,width[i]);
        }
        if (n<1 || n>1002001) throw new IllegalArgumentException("Grid out of bounds");
        Object[] values = new Object[len];
        HashSet<Object> reached=new HashSet<>(), required=new HashSet<>();
        MessageDigest trace = MessageDigest.getInstance("SHA-256");
        for (long i=0; i<n; ++i) {
            long offset=i;
            for (int j=len-1; j>=0; --j) {
                values[j]=box(lo[j]+offset%width[j],types[j]);
                offset/=width[j];
            }
            if (!spec.applies(values)) continue;
            ++admitted;
            long tick=System.nanoTime();
            Observation observed=execute(method, values);
            trace.update((i+"\t"+observed.wire()+"\n").getBytes(StandardCharsets.UTF_8));
            executeNs+=System.nanoTime()-tick;
            Object output=spec.project(observed.value(), observed.exception());
            boolean returned=output!=NO_RETURN;
            if (returned) reached.add(output);
            boolean accepted=returned && spec.allows(values, output), covered=false;
            for (Object candidate: spec.candidates(values)) {
                if (spec.allows(values,candidate)) {
                    required.add(candidate);
                    if (Objects.equals(output, candidate)) covered=true;
                }
            }
            if (accepted && !covered) throw new AssertionError("Incomplete output cover");
            if (!accepted && bad==-1) bad=i;
        }
        int absent=0;
        for (Object expected: required) if (!reached.contains(expected)) ++absent;
        out.println(n+"\t"+admitted+"\t"+bad+"\t"+absent+"\t"+required.size()+"\t"+reached.size()+"\t"+HexFormat.of().formatHex(trace.digest()));
    }

    public static void main(String[] args) throws Exception {
        PrintStream out=System.out;
        System.setOut(new PrintStream(OutputStream.nullOutputStream(),false,StandardCharsets.UTF_8));
        Locale.setDefault(Locale.ROOT);
        Class<?>[] types=args[2].isEmpty()? new Class<?>[0] : Arrays.stream(args[2].split(",")).map(TYPES::get).toArray(Class<?>[]::new);
        Method m=Class.forName(args[0]).getDeclaredMethod(args[1],types);
        m.setAccessible(true);
        Guard predicate=(Guard)Class.forName(args[3]).getConstructor().newInstance();
        long start=System.nanoTime();
        if (predicate instanceof Spec finite) {
            grid(m,finite,args,out);
        } else {
            long setup=System.nanoTime();
            Method copy=instrument(m);
            setupNs=System.nanoTime()-setup;
            BufferedReader in=new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
            for (String line; (line=in.readLine())!=null;) {
                String[] row=line.split(",",-1);
                Object[] input=new Object[types.length];
                for (int i=0;i<types.length;i++) input[i]=argument(types[i], row[i]);
                if (!predicate.applies(input)) throw new IllegalArgumentException("Witness outside T: "+line);
                long tick=System.nanoTime();
                Observation ordinary=execute(m,input);
                String traced=recordPath(copy,input,ordinary);
                executeNs+=System.nanoTime()-tick;
                out.println(show(ordinary)+"\t"+traced);
            }
        }
        long end=System.nanoTime();
        out.println("profile_ns\t"+executeNs+"\t"+setupNs);
        out.println("inside_ns\t"+(end-start));
    }
}
