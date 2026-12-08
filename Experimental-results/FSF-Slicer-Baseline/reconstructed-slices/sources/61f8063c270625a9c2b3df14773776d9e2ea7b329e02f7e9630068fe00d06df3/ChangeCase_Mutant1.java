public class ChangeCase_Mutant1 {

    public static char changeCase(char c) {
        char result = ' ';
        if (c < 'a') {
        } else if (c >= 'z') {
            result = (char) (c - 'a' + 'A');
        }
        return result;
    }
}
