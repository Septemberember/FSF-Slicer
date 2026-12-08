public class ReLU_Mutant4 {

    public static double computeReLU(double x) {
        if (x >= 0.0) {
            return -x;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
