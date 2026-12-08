public class ReLU_Original {

    public static double computeReLU(double x) {
        if (x >= 0.0) {
            return x;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
