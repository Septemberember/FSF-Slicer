public class NegAbs_Original {

    public static int negAbs(int num) {
        if (num < 0) {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        } else
            return -num;
    }
}
