import com.github.javaparser.StaticJavaParser;
import com.github.javaparser.ast.*;
import com.github.javaparser.ast.body.*;
import com.github.javaparser.ast.expr.*;
import com.github.javaparser.ast.stmt.*;
import java.nio.file.*;
import java.util.*;

public final class TraceProjection {
    final Set<Integer> selected = new TreeSet<>();
    final Map<String, Integer> observed = new TreeMap<>();
    final Set<String> live = new HashSet<>();
    final Set<Statement> keep = Collections.newSetFromMap(new IdentityHashMap<>());
    int collapsed;
    int removed;

    TraceProjection(String nativeLines, String branches) {
        for (String value : nativeLines.split(",")) selected.add(Integer.valueOf(value));
        if (!branches.equals("-")) {
            for (String pair : branches.split(",")) {
                String[] p = pair.split("=");
                observed.put(p[0], Integer.valueOf(p[1]));
            }
        }
    }

    static MethodDeclaration target(CompilationUnit cu, String method) {
        var methods = cu.findAll(MethodDeclaration.class, m -> m.getNameAsString().equals(method));
        if (methods.size() != 1) throw new IllegalArgumentException(method);
        return methods.getFirst();
    }

    static String key(Node n) {
        var p = n.getBegin().orElseThrow();
        return p.line + ":" + p.column;
    }

    static boolean simple(Expression e) {
        if (e instanceof NameExpr || e instanceof LiteralExpr) return true;
        if (e instanceof EnclosedExpr a) return simple(a.getInner());
        if (e instanceof UnaryExpr u)
            return !Set.of("++","--").contains(u.getOperator().asString()) && simple(u.getExpression());
        if (e instanceof CastExpr c) return c.getType().isPrimitiveType() && simple(c.getExpression());
        if (e instanceof BinaryExpr b)
            return !Set.of("/","%").contains(b.getOperator().asString()) &&
                   simple(b.getLeft()) && simple(b.getRight());
        return false;
    }

    static boolean sensitive(Node n) {
        if (!n.findAll(ArrayAccessExpr.class).isEmpty() || !n.findAll(ObjectCreationExpr.class).isEmpty()
            || !n.findAll(ArrayCreationExpr.class).isEmpty()) return true;
        for (var m : n.findAll(MethodCallExpr.class))
            if (!m.getScope().map(Object::toString).orElse("").equals("System.out")) return true;
        for (var b : n.findAll(BinaryExpr.class))
            if (Set.of("/","%").contains(b.getOperator().asString())) return true;
        for (var a : n.findAll(AssignExpr.class))
            if (Set.of("/=","%=").contains(a.getOperator().asString()) || !a.getTarget().isNameExpr()) return true;
        return false;
    }

    static Expression watch(Node x, Expression condition) {
        var m = new MethodCallExpr(new NameExpr("BranchLog"), "test");
        m.addArgument(new StringLiteralExpr(key(x)));
        m.addArgument(condition.clone());
        return m;
    }

    static void instrument(CompilationUnit cu, MethodDeclaration method) {
        for (IfStmt x : method.findAll(IfStmt.class)) x.setCondition(watch(x,x.getCondition()));
        for (WhileStmt x : method.findAll(WhileStmt.class)) x.setCondition(watch(x,x.getCondition()));
        for (ForStmt x : method.findAll(ForStmt.class)) x.getCompare().ifPresent(c -> x.setCompare(watch(x,c)));
        for (SwitchStmt x : method.findAll(SwitchStmt.class)) {
            for (SwitchEntry entry : x.getEntries())
                entry.getStatements().add(0, StaticJavaParser.parseStatement("BranchLog.test(\"" + key(entry) + "\",true);"));
        }
    }

    boolean hit(Node node) {
        return node.getRange().map(r -> selected.stream().anyMatch(i -> i >= r.begin.line && i <= r.end.line)).orElse(false);
    }

    static boolean stops(Statement s) {
        if (s.isThrowStmt() || s.isReturnStmt() || s.isBreakStmt() || s.isContinueStmt()) return true;
        if (s instanceof BlockStmt b) return !b.isEmpty() && stops(b.getStatements().get(b.getStatements().size()-1));
        if (s instanceof IfStmt x) return stops(x.getThenStmt()) && x.getElseStmt().map(TraceProjection::stops).orElse(false);
        return false;
    }

    static void append(BlockStmt target, Statement s) {
        if (s instanceof BlockStmt b && b.findAll(VariableDeclarator.class).isEmpty())
            new ArrayList<>(b.getStatements()).forEach(target::addStatement);
        else target.addStatement(s);
    }

    static boolean updatesGuard(IfStmt branch) {
        if (branch.getElseStmt().isPresent() || stops(branch.getThenStmt())) return false;
        var tested = new HashSet<String>();
        branch.getCondition().findAll(NameExpr.class).forEach(n -> tested.add(n.getNameAsString()));
        for (AssignExpr a : branch.getThenStmt().findAll(AssignExpr.class))
            if (a.getTarget().isNameExpr() && tested.contains(a.getTarget().asNameExpr().getNameAsString())) return true;
        for (UnaryExpr u : branch.getThenStmt().findAll(UnaryExpr.class))
            if (Set.of("++","--").contains(u.getOperator().asString()) && tested.contains(u.getExpression().toString())) return true;
        return false;
    }

    static boolean simpleLoopTest(Expression e) {
        return simple(e) && e.findAll(BinaryExpr.class).stream().noneMatch(
            test -> Set.of("&&","||").contains(test.getOperator().asString()));
    }

    static boolean localInitialization(Expression e) {
        if (!(e instanceof VariableDeclarationExpr d)) return false;
        for (VariableDeclarator v : d.getVariables())
            if (v.getInitializer().isPresent() && !simple(v.getInitializer().get())) return false;
        return true;
    }

    Statement specialize(Statement s) {
        if (s instanceof BlockStmt b) {
            BlockStmt result = new BlockStmt();
            for (Statement child : b.getStatements()) {
                Statement p = specialize(child);
                append(result, p);
                if (stops(p)) break;
            }
            return result;
        }
        if (s instanceof IfStmt x) {
            int mask = observed.getOrDefault(key(x), 0);
            if (!updatesGuard(x) && simple(x.getCondition()) && (mask == 1 || mask == 2)) {
                collapsed++;
                return specialize(mask == 2 ? x.getThenStmt() : x.getElseStmt().orElse(new BlockStmt()));
            }
            IfStmt y = x.clone();
            y.setThenStmt(specialize(x.getThenStmt()));
            x.getElseStmt().ifPresent(a -> y.setElseStmt(specialize(a)));
            return y;
        }
        if (s instanceof WhileStmt x) {
            if (observed.getOrDefault(key(x),0) == 1 && simpleLoopTest(x.getCondition())) {
                collapsed++;
                return new BlockStmt();
            }
        }
        if (s instanceof ForStmt x) {
            if (observed.getOrDefault(key(x),0) == 1 && x.getCompare().map(TraceProjection::simpleLoopTest).orElse(false)
                && x.getInitialization().stream().allMatch(TraceProjection::localInitialization)) {
                collapsed++;
                return new BlockStmt();
            }
        }
        if (s instanceof SwitchStmt x && simple(x.getSelector())) {
            var arms = x.getEntries().stream().filter(a -> observed.containsKey(key(a))).toList();
            if (arms.size() == 1 && !arms.getFirst().getStatements().isEmpty()) {
                var statements = arms.getFirst().getStatements();
                if (stops(statements.get(statements.size()-1))) {
                    BlockStmt b = new BlockStmt();
                    for (Statement stmt : statements) {
                        if (stmt.isBreakStmt()) break;
                        b.addStatement(specialize(stmt));
                    }
                    collapsed++;
                    return b;
                }
            }
        }
        return s.clone();
    }

    void reads(Node n) {
        n.findAll(NameExpr.class).forEach(e -> live.add(e.getNameAsString()));
    }

    boolean writesLive(Expression e) {
        if (e instanceof VariableDeclarationExpr v)
            return v.getVariables().stream().anyMatch(x -> live.contains(x.getNameAsString()));
        if (e instanceof AssignExpr a && a.getTarget().isNameExpr())
            return live.contains(a.getTarget().asNameExpr().getNameAsString());
        if (e instanceof UnaryExpr u && u.getExpression().isNameExpr())
            return live.contains(u.getExpression().asNameExpr().getNameAsString());
        return false;
    }

    boolean collect(Statement s) {
        if (s instanceof BlockStmt b) {
            boolean active = false;
            for (Statement item : b.getStatements()) active |= collect(item);
            return active;
        }
        if (s instanceof IfStmt x) {
            boolean active = collect(x.getThenStmt());
            active |= x.getElseStmt().map(this::collect).orElse(false);
            if (!active && !hit(x.getCondition()) && !sensitive(x.getCondition())) return false;
            reads(x.getCondition());
        } else if (s instanceof ExpressionStmt e) {
            if (!hit(e) && !sensitive(e) && !writesLive(e.getExpression())) return false;
            reads(e);
        } else {
            reads(s);
        }
        keep.add(s);
        return true;
    }

    Statement rebuild(Statement s) {
        if (s instanceof BlockStmt b) {
            BlockStmt result = new BlockStmt();
            for (Statement item : b.getStatements()) {
                if (keep.contains(item) || item.isBlockStmt()) append(result, rebuild(item));
                else removed++;
            }
            return result;
        }
        if (s instanceof IfStmt x) {
            IfStmt y = x.clone();
            Statement yes = x.getThenStmt();
            y.setThenStmt(keep.contains(yes) || yes.isBlockStmt() ? rebuild(yes) : new BlockStmt());
            x.getElseStmt().ifPresent(b -> {
                if (b.isBlockStmt() || keep.contains(b)) y.setElseStmt(rebuild(b));
                else y.removeElseStmt();
            });
            return y;
        }
        return s.clone();
    }

    void slice(MethodDeclaration m) {
        BlockStmt body = specialize(m.getBody().orElseThrow()).asBlockStmt();
        int size;
        do {
            size = live.size() + keep.size();
            collect(body);
        } while (live.size()+keep.size()!=size);
        m.setBody(rebuild(body).asBlockStmt());
    }

    public static void main(String[] args) throws Exception {
        StaticJavaParser.getConfiguration().setAttributeComments(false);
        List<String> receipts = new ArrayList<>();
        for (String line : Files.readAllLines(Path.of(args[1]))) {
            String[] row = line.split("\\t");
            CompilationUnit cu = StaticJavaParser.parse(Path.of(row[0]));
            MethodDeclaration m = target(cu,row[1]);
            if (args[0].equals("watch")) {
                instrument(cu,m);
                cu.setPackageDeclaration(row[3]);
                cu.addImport("audit.BranchLog");
            } else {
                TraceProjection projection = new TraceProjection(row[3],row[4]);
                projection.slice(m);
                receipts.add(row[5]+"\t"+projection.collapsed+"\t"+projection.removed);
            }
            Path dest = Path.of(row[2]);
            Files.createDirectories(dest.getParent());
            Files.writeString(dest,cu.toString());
        }
        if (args[0].equals("project")) Files.write(Path.of(args[2]),receipts);
    }
}
