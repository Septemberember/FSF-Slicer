public class ChangeCase_Mutant2 {

    public static char changeCase(char c) {
        char result;
        result = (char) ((c - 'A') + 'a');
        return result;
    }
}
