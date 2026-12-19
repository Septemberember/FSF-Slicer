public final class CalculatorReplay {
    static int scenario(char op, int b) {
        return switch (op) {
            case '+' -> 1;
            case '-' -> 2;
            case '*' -> 3;
            case '/' -> b == 0 ? 5 : 4;
            case '%' -> b == 0 ? 7 : 6;
            default -> 8;
        };
    }

    public static void main(String[] args) {
        int requested = Integer.parseInt(args[0]);
        int[] operands = {Integer.MIN_VALUE, -21, -3, -1, 0, 1, 3, 21, Integer.MAX_VALUE};
        for (char op : new char[]{'+', '-', '*', '/', '%', '?', 0, Character.MAX_VALUE}) {
            for (int a : operands) for (int b : operands) {
                int t = scenario(op, b);
                if (requested != 0 && t != requested) continue;
                String out;
                try {
                    out = Integer.toString(Calculator.calculate(a, b, op));
                } catch (RuntimeException ex) {
                    out = ex.getClass().getSimpleName() + ":" + ex.getMessage();
                }
                System.out.println("T" + t + "," + a + "," + b + "," + (int) op + "," + out);
            }
        }
    }
}
