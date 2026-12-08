public class NumberOfCuts_Mutant2 {

    public static int numberOfCuts(int n) {
        if (n == 1) {
        }
        if (n % 2 == 1) {
            return n / 2;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
