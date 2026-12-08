public class AbsSeq_Mutant3 {

    public static int Abs(int num) {
        if (num != 0) {
            return -num;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
