public class NumberOfCuts_Mutant5 {

    public static int numberOfCuts(int n) {
        if (n == 1) {
        }
        if (n % 2 == 0) {
            return n - 1;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
