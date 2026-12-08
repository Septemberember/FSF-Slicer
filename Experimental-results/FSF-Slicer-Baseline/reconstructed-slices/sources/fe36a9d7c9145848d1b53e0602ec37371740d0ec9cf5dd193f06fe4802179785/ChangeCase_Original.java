public class ChangeCase_Original {

    public static char changeCase(char c) {
        char result = ' ';
        if (c > 'z') {
        } else if (c >= 'a') {
        } else if (c > 'Z') {
        } else if (c >= 'A') {
            result = (char) (c - 'A' + 'a');
        }
        return result;
    }
}
