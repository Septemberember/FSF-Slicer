public class ChangeCase_Original {

    public static char changeCase(char c) {
        char result = ' ';
        result = (char) ((c - 'A') + 'a');
        return result;
    }
}
