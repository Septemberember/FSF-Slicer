public class GetLowCaseLoop_M4 {

    public static char getLowCase(char c) {
        char t = 'f';
        while (((t <= 'z') && (t != ((c - 'A') + 'a')))) {
            t++;
        }
        return t;
    }
}
