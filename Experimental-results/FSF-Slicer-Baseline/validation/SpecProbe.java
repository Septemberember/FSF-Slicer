import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;

class SpecProbe {
    static final PrintStream log = System.out;

    interface Program { Object call() throws Exception; }
    interface Predicate { boolean eval(Object value, Class<?> error); }

    static String side(Program program, Predicate predicate) {
        Object value = null;
        Class<?> error = null;
        try { value = program.call(); }
        catch (Exception failure) { error = failure.getClass(); }
        String verdict;
        try { verdict = Boolean.toString(predicate.eval(value, error)); }
        catch (RuntimeException e) { verdict = "error:" + e.getClass().getName(); }
        String display;
        if (error != null) display = "throw:" + error.getName();
        else if (value instanceof String s)
            display = "b64:" + Base64.getEncoder().encodeToString(s.getBytes(StandardCharsets.UTF_8));
        else if (value instanceof Character c) display = Integer.toString(c);
        else display = String.valueOf(value);
        return display + "\t" + verdict;
    }

    public static void main(String[] args) {
        System.setOut(new PrintStream(java.io.OutputStream.nullOutputStream()));
        RunAll.run();
    }
}
