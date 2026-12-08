public class GetUpCaseLoop_Mutant2 {

    public static char getUpCase(char c) {
        if (c < 'a' || c > 'z') {
            return 0;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
