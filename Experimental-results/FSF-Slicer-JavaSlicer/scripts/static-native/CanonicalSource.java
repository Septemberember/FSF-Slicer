import com.github.javaparser.StaticJavaParser;
import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.stmt.IfStmt;
import java.nio.file.*;
import java.util.*;

/** One uniform rule: else { if (...) ... } -> else if (...) ... .
 * No expression, statement, declaration, branch or observation is removed.
 * The removed block has exactly one if statement and no directly scoped declaration.
 */
public class CanonicalSource {
  public static void main(String[] args) throws Exception {
    CompilationUnit cu=StaticJavaParser.parse(Path.of(args[0]));
    cu.getAllContainedComments().forEach(c->c.remove());cu.removeComment();
    int changed=0;
    List<IfStmt> nodes=new ArrayList<>(cu.findAll(IfStmt.class));Collections.reverse(nodes);
    for(IfStmt node:nodes) {
      var alternative=node.getElseStmt();
      if(alternative.isEmpty()||!alternative.get().isBlockStmt())continue;
      var statements=alternative.get().asBlockStmt().getStatements();
      if(statements.size()==1&&statements.get(0).isIfStmt()) {
        node.setElseStmt(statements.get(0).clone());changed++;
      }
    }
    Path dest=Path.of(args[1]);Files.createDirectories(dest.getParent());
    Files.writeString(dest,cu.toString());System.out.println("canonicalized_else_blocks="+changed);
  }
}
