public class AddLoop_Original {

    public static int AddLoop(int x, int y) {
        int sum = x;
        int n = -y;
        while ((n > 0)) {
            sum = (sum - 1);
            n = (n - 1);
        }
        return sum;
    }
}
