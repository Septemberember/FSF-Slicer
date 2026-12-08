public class ChangeCase_Mutant5 {

    public static char changeCase(char c) {
        char result = ' ';
        if (c > 'z') {
        } else if (c >= 'a') {
        } else if (c > 'Z') {
        } else if (c >= 'A') {
        } else {
            result = c;
        }
        return result;
    }
}
