public class AbsSeq_Mutant4 {

    public static int Abs(int num) {
        if (num < 0) {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        } else {
            return num;
        }
    }
}
