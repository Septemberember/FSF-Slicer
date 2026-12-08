public class ChangeCase_Mutant2 {

    public static char changeCase(char c) {
        char result;
        if (c > 'z') {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        } else if (c >= 'a') {
            result = (char) (c - 'a' + 'A');
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
        return result;
    }
}
