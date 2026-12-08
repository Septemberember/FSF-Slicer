import com.github.javaparser.StaticJavaParser;
import com.github.javaparser.ast.*;
import com.github.javaparser.ast.body.*;
import com.github.javaparser.ast.stmt.*;
import es.upv.mist.slicing.graphs.jsysdg.JSysDG;
import es.upv.mist.slicing.slicing.*;
import es.upv.mist.slicing.nodes.GraphNode;
import es.upv.mist.slicing.utils.StaticTypeSolver;
import java.nio.file.*;
import java.util.*;
import java.nio.charset.StandardCharsets;

/** Adapter around the original JSysDG implementation. All target return statements
 * are slicing observations; no FSF predicate, throws, or graph changes are added. */
public class FullSourceTools {
  static CompilationUnit parse(Path p) throws Exception {
    CompilationUnit cu=StaticJavaParser.parse(p);
    cu.getAllContainedComments().forEach(c->c.remove()); cu.removeComment();
    return cu;
  }
  static String encode(String x) {return Base64.getEncoder().encodeToString(x.getBytes(StandardCharsets.UTF_8));}
  public static void main(String[] args) throws Exception {
    if(args[0].equals("normalize")) {
      Path src=Path.of(args[1]), out=Path.of(args[2]);
      Files.createDirectories(out.getParent()); Files.writeString(out,parse(src).toString()); return;
    }
    Path src=Path.of(args[1]), dest=Path.of(args[3]), info=Path.of(args[4]); String methodName=args[2];
    StaticJavaParser.getConfiguration().setAttributeComments(false);
    StaticTypeSolver.addTypeSolverJRE();
    CompilationUnit cu=parse(src);
    List<MethodDeclaration> matches=cu.findAll(MethodDeclaration.class).stream().filter(m->m.getNameAsString().equals(methodName)).toList();
    if(matches.size()!=1) throw new IllegalArgumentException("Target method not unique: "+matches.size());
    MethodDeclaration method=matches.get(0);
    List<Integer> lines=new ArrayList<>();
    method.findAll(ReturnStmt.class).stream().filter(n->n.findAncestor(MethodDeclaration.class).orElse(null)==method).forEach(n->lines.add(n.getBegin().orElseThrow().line));
    if(lines.isEmpty()) throw new IllegalArgumentException("No return observation site");
    JSysDG sdg=new JSysDG(); sdg.build(new NodeList<>(cu));
    Set<GraphNode<?>> seeds=new HashSet<>();
    for(int line:lines) seeds.addAll(new FileLineSlicingCriterion(src.toFile(),line,null).findNode(sdg));
    if(seeds.isEmpty()) throw new IllegalStateException("Return criteria selected no graph nodes");
    Slice slice=sdg.slice(g->seeds);
    Files.createDirectories(dest); Files.createDirectories(info);
    int units=0;
    for(CompilationUnit result:slice.toAst()) {
      result.getAllContainedComments().forEach(c->c.remove()); result.removeComment();
      Files.writeString(dest.resolve(src.getFileName()),result.toString()); units++;
    }
    List<String> rows=new ArrayList<>(); rows.add("node_id\tseed\tin_slice\tstart_line\tend_line\tast_kind\tlabel_base64\tast_base64");
    List<GraphNode<?>> nodes=new ArrayList<>(sdg.vertexSet()); Collections.sort(nodes);
    for(GraphNode<?> n:nodes) {
      var ast=n.getAstNode(); var range=ast==null?Optional.<com.github.javaparser.Range>empty():ast.getRange();
      rows.add(n.getId()+"\t"+seeds.contains(n)+"\t"+slice.getGraphNodes().contains(n)+"\t"+(range.isPresent()?range.get().begin.line:0)+"\t"+(range.isPresent()?range.get().end.line:0)+"\t"+(ast==null?"SyntheticNoAst":ast.getClass().getSimpleName())+"\t"+encode(n.getLabel())+"\t"+encode(ast==null?"":ast.toString()));
    }
    Files.write(info.resolve("graph_nodes.tsv"),rows);
    Files.writeString(info.resolve("graph_summary.txt"),"criteria="+lines+"\nseeds="+seeds.size()+"\ngraph_nodes="+sdg.vertexSet().size()+"\ngraph_edges="+sdg.edgeSet().size()+"\nslice_nodes="+slice.getGraphNodes().size()+"\noutput_units="+units+"\n");
    System.out.println("criteria="+lines+"; seeds="+seeds.size()+"; graph_nodes="+sdg.vertexSet().size()+"; slice_nodes="+slice.getGraphNodes().size());
  }
}
