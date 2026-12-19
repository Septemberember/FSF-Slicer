public final class CubeOracle {
    static boolean permits(int variant, int x, int n) {
        if (x <= 0) return n == -1;
        int lower = ((n - 1) * (n - 1) * n * n) / 4;
        int upper = (n * n * (n + 1) * (n + 1)) / 4;
        boolean lowerOK = variant == 2 || variant == 4 ? lower <= x : lower < x;
        boolean upperOK = variant == 3 || variant == 4 ? x < upper : x <= upper;
        return lowerOK && upperOK;
    }

    public static void main(String[] args) {
        int variant = Integer.parseInt(args[0]);
        int first = Integer.parseInt(args[1]);
        int last = Integer.parseInt(args[2]);
        for (int x = first; x <= last; ++x) {
            int mask = 0;
            for (int n = -1; n <= 10; ++n) {
                if (permits(variant, x, n)) mask |= 1 << (n + 1);
            }
            System.out.printf("%d,%d,%d%n", x, UserInputProgram.smallestCubeSumIndex(x), mask);
        }
    }
}
