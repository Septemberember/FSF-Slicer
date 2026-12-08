public class GetUpCaseLoop {

    public static char getUpCase(char c) {
        char t = 'F';
        while (((t >= 'A') && (t != ((c - 'a') + 'A')))) {
            t--;
        }
        return t;
    }
}
