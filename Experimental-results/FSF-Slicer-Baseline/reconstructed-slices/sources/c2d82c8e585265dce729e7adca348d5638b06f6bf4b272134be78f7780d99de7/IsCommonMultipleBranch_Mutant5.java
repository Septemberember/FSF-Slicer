public class IsCommonMultipleBranch_Mutant5 {

    public static boolean isCommonMultiple(int a, int b, int m) {
        if (m % a != 0) {
        }
        if (m % b != 0) {
            return false;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
