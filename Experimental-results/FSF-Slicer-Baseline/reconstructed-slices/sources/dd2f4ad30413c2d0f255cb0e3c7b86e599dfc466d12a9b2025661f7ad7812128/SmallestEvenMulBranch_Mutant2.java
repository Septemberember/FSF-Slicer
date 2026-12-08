public class SmallestEvenMulBranch_Mutant2 {

    public static int smallestEvenMultiple(int n) {
        if (n % 2 == 0) {
            return n + 1;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
