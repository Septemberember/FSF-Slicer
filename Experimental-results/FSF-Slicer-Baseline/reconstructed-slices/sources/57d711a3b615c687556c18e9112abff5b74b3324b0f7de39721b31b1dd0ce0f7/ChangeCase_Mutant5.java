public class ChangeCase_Mutant5 {

    public static char changeCase(char c) {
        char result = ' ';
        if (c > 'z') {
        } else if (c >= 'a') {
        } else if (c > 'Z') {
            result = c;
        }
        return result;
    }
}
