public class GetLowCaseLoop_M1 {

    public static char getLowCase(char c) {
        char t = 'z';
        while (((t >= 'f') && (t != ((c - 'A') + 'a')))) {
            t--;
        }
        return t;
    }
}
