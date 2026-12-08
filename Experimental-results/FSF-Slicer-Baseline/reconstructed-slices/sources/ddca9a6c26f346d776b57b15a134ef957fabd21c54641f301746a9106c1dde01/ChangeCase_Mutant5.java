public class ChangeCase_Mutant5 {

    public static char changeCase(char c) {
        char result = ' ';
        result = (char) (('a' - 'A') + c);
        return result;
    }
}
