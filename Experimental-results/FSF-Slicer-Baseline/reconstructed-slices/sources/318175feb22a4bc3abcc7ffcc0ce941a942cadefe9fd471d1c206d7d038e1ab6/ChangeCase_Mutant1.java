public class ChangeCase_Mutant1 {

    public static char changeCase(char c) {
        char result = ' ';
        if (c < 'a') {
            result = c;
        }
        return result;
    }
}
