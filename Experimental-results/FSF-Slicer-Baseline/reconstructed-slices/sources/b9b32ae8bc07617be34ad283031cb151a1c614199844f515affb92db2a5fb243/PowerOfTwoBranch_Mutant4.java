public class PowerOfTwoBranch_Mutant4 {

    public static boolean isPowerOfTwo(int n) {
        if (n <= 0) {
            return false;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
