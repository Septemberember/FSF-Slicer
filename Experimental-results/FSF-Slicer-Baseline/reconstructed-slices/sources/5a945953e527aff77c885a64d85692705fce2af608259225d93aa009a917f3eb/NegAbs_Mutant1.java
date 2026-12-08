public class NegAbs_Mutant1 {

    public static int negAbs(int num) {
        if (num <= 0)
            return num;
        else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
