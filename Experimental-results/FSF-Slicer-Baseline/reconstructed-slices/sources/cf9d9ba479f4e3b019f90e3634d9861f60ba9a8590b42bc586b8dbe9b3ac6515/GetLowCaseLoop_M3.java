public class GetLowCaseLoop_M3 {

    public static char getLowCase(char c) {
        char t = 'a';
        while (((t <= 'z') && (t != ((c - 'A') + 'a')))) {
            t++;
        }
        return t;
    }
}
