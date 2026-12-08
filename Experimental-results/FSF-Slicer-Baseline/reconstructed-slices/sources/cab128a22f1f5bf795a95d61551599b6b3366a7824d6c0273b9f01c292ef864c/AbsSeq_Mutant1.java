public class AbsSeq_Mutant1 {

    public static int Abs(int num) {
        if (num <= 0) {
            num = -num;
            return num;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
