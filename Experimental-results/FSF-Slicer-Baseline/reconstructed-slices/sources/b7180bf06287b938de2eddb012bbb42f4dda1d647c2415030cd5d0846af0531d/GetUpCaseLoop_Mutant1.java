public class GetUpCaseLoop_Mutant1 {

    public static char getUpCase(char c) {
        if (c < 'a' || c > 'f') {
            return 0;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
