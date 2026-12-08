public class DivisionOverflow_Mutant4 {

    public static int division_test_fail_overflow(int nom, int denom) {
        if (denom != 0) {
            int tmp = nom / denom;
            return tmp;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
