public class ChangeCase_Mutant5 {

    public static char changeCase(char c) {
        char result = ' ';
        if (c > 'z') {
        } else if (c >= 'a') {
            result = (char) ('a' - 'A' + c);
        }
        return result;
    }
}
