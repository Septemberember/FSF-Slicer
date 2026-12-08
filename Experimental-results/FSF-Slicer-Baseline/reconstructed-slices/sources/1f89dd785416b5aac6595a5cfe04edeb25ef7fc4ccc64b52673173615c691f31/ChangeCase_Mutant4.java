public class ChangeCase_Mutant4 {

    public static char changeCase(char c) {
        char result = ' ';
        result = (char) ((c - 'a') + 'A');
        return result;
    }
}
