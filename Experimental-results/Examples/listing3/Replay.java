import java.io.*;
import java.nio.charset.StandardCharsets;

public final class Replay {
    public static void main(String[] args) throws Exception {
        PrintStream results = System.out;
        for (int x = -20; x <= 784; x++) {
            System.setIn(new ByteArrayInputStream((x + "\n").getBytes(StandardCharsets.US_ASCII)));
            ByteArrayOutputStream captured = new ByteArrayOutputStream();
            System.setOut(new PrintStream(captured, true, StandardCharsets.UTF_8));
            UserInputProgram.main(new String[0]);
            String out = captured.toString(StandardCharsets.UTF_8).strip();
            String prefix = "Enter a number: " + (x <= 0 ? "error = " : "n = ");
            if (!out.startsWith(prefix)) throw new IllegalStateException(out);
            results.println(x + "," + Integer.parseInt(out.substring(prefix.length())));
        }
    }
}
