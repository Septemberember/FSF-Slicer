public class IsCommonFactorBranch_Original {

    public static boolean isCommonFactor(int a, int b, int factor) {
        if (a % factor != 0) {
        }
        if (b % factor != 0) {
            return false;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
