public class GetUpCaseLoop_Mutant1 {

    public static char getUpCase(char c) {
        char t = 'F';
        while (((t >= 'A') && (t != ((c - 'a') + 'A')))) {
            t--;
        }
        return t;
    }
}
