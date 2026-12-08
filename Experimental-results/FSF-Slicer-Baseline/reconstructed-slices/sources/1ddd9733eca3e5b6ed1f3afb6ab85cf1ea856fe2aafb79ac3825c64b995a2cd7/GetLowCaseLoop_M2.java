public class GetLowCaseLoop_M2 {

    public static char getLowCase(char c) {
        char t = 'f';
        while (((t >= 'a') && (t != ((c - 'A') + 'a')))) {
            t--;
        }
        return t;
    }
}
