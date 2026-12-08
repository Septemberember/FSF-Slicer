public class NumberOfCuts_Mutant4 {

    public static int numberOfCuts(int n) {
        if (n == 2) {
        }
        if (n % 2 == 0) {
            return n / 2;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
