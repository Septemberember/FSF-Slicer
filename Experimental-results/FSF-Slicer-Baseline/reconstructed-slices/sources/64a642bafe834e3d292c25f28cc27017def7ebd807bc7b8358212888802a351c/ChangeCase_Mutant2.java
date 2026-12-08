public class ChangeCase_Mutant2 {

    public static char changeCase(char c) {
        char result;
        if (c > 'z') {
            result = c;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
        return result;
    }
}
