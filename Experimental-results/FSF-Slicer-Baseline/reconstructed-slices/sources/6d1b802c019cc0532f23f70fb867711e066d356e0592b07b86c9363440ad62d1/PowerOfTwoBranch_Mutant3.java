public class PowerOfTwoBranch_Mutant3 {

    public static boolean isPowerOfTwo(int n) {
        if (n <= 0) {
            return true;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
