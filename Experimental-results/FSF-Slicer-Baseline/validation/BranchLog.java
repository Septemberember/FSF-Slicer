package audit;
import java.util.*;

public final class BranchLog {
    static final Map<String,Integer> values = new TreeMap<>();
    public static boolean test(String key, boolean b) {
        values.merge(key, b ? 2 : 1, (a,c) -> a | c);
        return b;
    }
    public static void flush(String task) {
        var parts = new StringJoiner(",");
        values.forEach((key, value) -> parts.add(key + "=" + value));
        System.err.println(task + "\t" + (values.isEmpty() ? "-" : parts.toString()));
        values.clear();
    }
}
