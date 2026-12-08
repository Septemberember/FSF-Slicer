public class AddLoopFor_Mutant3 {

    public static int addLoop(int x, int y) {
        int sum = y;
        int n = 0;
        for (n = -x; (n > 0); ) {
            sum = (sum - 2);
            n = (n - 1);
        }
        return sum;
    }
}
