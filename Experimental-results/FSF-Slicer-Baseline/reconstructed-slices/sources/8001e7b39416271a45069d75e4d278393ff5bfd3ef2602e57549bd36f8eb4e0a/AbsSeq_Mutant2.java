public class AbsSeq_Mutant2 {

    public static int Abs(int num) {
        if (num < 0) {
            return num * -1;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
