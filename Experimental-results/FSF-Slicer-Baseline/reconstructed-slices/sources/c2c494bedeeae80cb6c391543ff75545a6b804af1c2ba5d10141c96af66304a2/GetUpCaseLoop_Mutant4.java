public class GetUpCaseLoop_Mutant4 {

    public static char getUpCase(char c) {
        char t = 'A';
        while (((t <= 'Z') && (t != ((c - 'a') + 'A')))) {
            t++;
        }
        return t;
    }
}
