public class GetUpCaseLoop_Mutant3 {

    public static char getUpCase(char c) {
        char t = 'F';
        while (((t <= 'Z') && (t != ((c - 'a') + 'A')))) {
            t++;
        }
        return t;
    }
}
