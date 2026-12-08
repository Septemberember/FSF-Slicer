public class NumberOfCuts_Mutant3 {

    public static int numberOfCuts(int n) {
        if (n == 1) {
        }
        if (n % 2 != 0) {
            return n / 2;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
