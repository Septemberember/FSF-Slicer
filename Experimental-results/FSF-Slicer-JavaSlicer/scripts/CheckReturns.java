import com.github.javaparser.StaticJavaParser;
import com.github.javaparser.ast.*;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.expr.*;
import com.github.javaparser.ast.stmt.*;
import es.upv.mist.slicing.graphs.sdg.SDG;
import es.upv.mist.slicing.graphs.augmented.*;
import es.upv.mist.slicing.graphs.exceptionsensitive.ESSDG;
import es.upv.mist.slicing.graphs.jsysdg.JSysDG;
import es.upv.mist.slicing.nodes.GraphNode;
import es.upv.mist.slicing.slicing.*;
import es.upv.mist.slicing.utils.StaticTypeSolver;
import java.nio.file.*;
import java.util.*;
import java.util.stream.Collectors;


public class CheckReturns {
    private static final List<String> graphs = List.of("JSysDG");

    static CompilationUnit parse(Path src) throws Exception {
        CompilationUnit cu = StaticJavaParser.parse(src);
        cu.getAllContainedComments().forEach(Node::remove);
        cu.removeComment();
        return cu;
    }

    static MethodDeclaration method(CompilationUnit cu, String name) {
        var matches = cu.findAll(MethodDeclaration.class, m -> m.getNameAsString().equals(name));
        if (matches.size() != 1) throw new IllegalArgumentException(name);
        return matches.get(0);
    }

    static List<ReturnStmt> sites(MethodDeclaration target) {
        return target.findAll(ReturnStmt.class,
            n -> n.findAncestor(MethodDeclaration.class).orElse(null) == target);
    }

    static String location(Node n) {
        var p = n.getBegin().orElseThrow();
        return p.line + ":" + p.column;
    }

    static String locations(List<ReturnStmt> nodes) {
        return nodes.stream().map(CheckReturns::location).collect(Collectors.joining(","));
    }

    static Set<GraphNode<?>> line(SDG g, Path p, Node n) {
        int l = n.getBegin().orElseThrow().line;
        return new FileLineSlicingCriterion(p.toFile(), l, null).findNode(g);
    }

    static boolean variableDivisor(Expression e) {
        while (e.isEnclosedExpr()) e = e.asEnclosedExpr().getInner();
        if (e.isUnaryExpr() && e.asUnaryExpr().getOperator() == UnaryExpr.Operator.MINUS)
            e = e.asUnaryExpr().getExpression();
        if (e.isIntegerLiteralExpr()) return e.asIntegerLiteralExpr().asNumber().longValue() == 0;
        if (e.isLongLiteralExpr()) return e.asLongLiteralExpr().asNumber().longValue() == 0;
        return true;
    }

    
    static boolean sensitive(Node n) {
        if (n instanceof ArrayAccessExpr || n instanceof ThrowStmt) return true;
        if (n instanceof MethodCallExpr c)
            return !c.getScope().map(Object::toString).orElse("").equals("System.out");
        if (n instanceof BinaryExpr b)
            return Set.of("/", "%").contains(b.getOperator().asString()) && variableDivisor(b.getRight());
        if (n instanceof AssignExpr a)
            return Set.of("/=", "%=").contains(a.getOperator().asString()) && variableDivisor(a.getValue());
        return false;
    }

    static CompilationUnit save(Slice s, Path dir, String tag, String name, String locs) throws Exception {
        var units = s.toAst();
        if (units.size() != 1) throw new IllegalStateException("Projection size " + units.size());
        CompilationUnit out = units.get(0);
        out.getAllContainedComments().forEach(Node::remove);
        out.removeComment();
        if (!locations(sites(method(out, name))).equals(locs))
            throw new IllegalStateException("Lost a selected return site");
        Files.writeString(dir.resolve(tag + ".java"), out.toString());
        CanonicalSource.main(new String[]{dir.resolve(tag + ".java").toString(),
                                          dir.resolve(tag + "-canonical.java").toString()});
        return out;
    }

    static void record(Path source, Path dir, String name, String kind) throws Exception {
        var cu = parse(source);
        MethodDeclaration target = method(cu, name);
        var returns = sites(target);
        if (returns.isEmpty()) throw new IllegalArgumentException("No return statement");
        String locs = locations(returns);
        SDG g = switch (kind) {
            case "JSysDG" -> new JSysDG();
            case "SDG" -> new SDG();
            case "ASDG" -> new ASDG();
            case "PSDG" -> new PSDG();
            case "ESSDG" -> new ESSDG();
            default -> throw new IllegalArgumentException(kind);
        };
        g.build(new NodeList<>(cu));
        Set<GraphNode<?>> seeds = new HashSet<>(), direct = new HashSet<>();
        Set<GraphNode<?>> union = new HashSet<>();
        List<String> perSite = new ArrayList<>();
        for (ReturnStmt r : returns) {
            var current = line(g, source, r);
            seeds.addAll(current);
            direct.add(g.findNodeByASTNode(r).orElseThrow());
            var partial = g.slice(graph -> current);
            union.addAll(partial.getGraphNodes());
            perSite.add(location(r) + "=" + partial.getGraphNodes().size());
        }
        Slice combined = g.slice(graph -> seeds);
        Slice precise = g.slice(graph -> direct);
        Slice separate = new Slice(seeds);
        separate.addAll(union);
        var raw = save(combined, dir, kind, name, locs);
        save(precise, dir, kind + "-direct", name, locs);
        save(separate, dir, kind + "-union", name, locs);
        var items = new ArrayList<String>();
        items.add("returns=" + locs);
        items.add("per_site_nodes=" + String.join(",", perSite));
        items.add("vertices=" + g.vertexSet().size());
        items.add("edges=" + g.edgeSet().size());
        items.add("seeds=" + seeds.size());
        items.add("direct_seeds=" + direct.size());
        items.add("slice_nodes=" + combined.getGraphNodes().size());
        items.add("direct_nodes=" + precise.getGraphNodes().size());
        items.add("union_nodes=" + union.size());
        items.add("same_direct_nodes=" + combined.equals(precise));
        items.add("same_union_nodes=" + combined.equals(separate));
        if (kind.equals("JSysDG")) {
            var kept = new HashSet<String>();
            method(raw, name).walk(n -> {
                if (sensitive(n) && n.getBegin().isPresent())
                    kept.add(n.getClass().getSimpleName() + "@" + location(n));
            });
            var extras = new TreeSet<String>();
            Set<GraphNode<?>> extended = new HashSet<>(seeds);
            target.walk(n -> {
                if (sensitive(n) && n.getBegin().isPresent()) {
                    String key = n.getClass().getSimpleName() + "@" + location(n);
                    if (kept.contains(key)) return;
                    extras.add(key);
                    extended.addAll(line(g, source, n));
                }
            });
            Slice guarded = g.slice(graph -> extended);
            save(guarded, dir, "restored", name, locs);
            items.add("lost_sites=" + String.join(",", extras));
            items.add("extended_seeds=" + extended.size());
            items.add("extended_nodes=" + guarded.getGraphNodes().size());
        }
        Files.write(dir.resolve(kind + ".txt"), items);
    }

    public static void main(String[] args) throws Exception {
        StaticJavaParser.getConfiguration().setAttributeComments(false);
        StaticTypeSolver.addTypeSolverJRE();
        for (String row: Files.readAllLines(Path.of(args[0]))) {
            String[] columns = row.split("\t");
            Path src = Path.of(columns[0]), dir = Path.of(columns[2]);
            Files.createDirectories(dir);
            Files.writeString(dir.resolve("input.java"),parse(src).toString());
            record(src, dir, columns[1], "JSysDG");
        }
    }
}
