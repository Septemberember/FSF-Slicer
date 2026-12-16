import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Locale;
import javax.tools.DiagnosticCollector;
import javax.tools.JavaCompiler;
import javax.tools.JavaFileObject;
import javax.tools.StandardJavaFileManager;
import javax.tools.ToolProvider;

public class CompileFamilies {
    public static void main(String[] args) throws IOException {
        JavaCompiler javac = ToolProvider.getSystemJavaCompiler();
        if (javac == null) throw new IOException("Full JDK required");
        Path empty = Files.createTempDirectory("slice-empty-classpath-");
        for (String line : Files.readAllLines(Path.of(args[0]), StandardCharsets.UTF_8)) {
            String[] pair = line.split("\\t", -1);
            Path src = Path.of(pair[0]);
            Path output = Files.createDirectories(Path.of(pair[1]));
            var diagnostics = new DiagnosticCollector<JavaFileObject>();
            try (StandardJavaFileManager fm = javac.getStandardFileManager(diagnostics, Locale.ROOT, StandardCharsets.UTF_8)) {
                var options = List.of("-encoding", "UTF-8", "-proc:none", "-d", output.toString(),
                                      "-classpath", empty.toString(), "-sourcepath", empty.toString());
                var ok = javac.getTask(null, fm, diagnostics, options, null,
                                       fm.getJavaFileObjects(src.toFile())).call();
                if (!ok) throw new IOException("javac failed at " + src + ": " + diagnostics.getDiagnostics());
            }
        }
        Files.delete(empty);
    }
}
