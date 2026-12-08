public class GetUpCaseLoop_Mutant3 {

    public static char getUpCase(char c) {
        if (c < 'f' || c > 'z') {
            return 0;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
