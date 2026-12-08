public class ChangeCase_Mutant4 {

    public static char changeCase(char c) {
        char result = ' ';
        if (c > 'z') {
        } else if (c > 'a') {
            result = (char) (c - 'a' + 'A');
        }
        return result;
    }
}
