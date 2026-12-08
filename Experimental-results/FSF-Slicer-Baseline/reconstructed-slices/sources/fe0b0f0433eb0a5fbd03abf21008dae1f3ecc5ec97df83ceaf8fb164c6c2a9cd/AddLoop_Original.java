public class AddLoop_Original {

    public static int AddLoop(int x, int y) {
        int sum = x;
        if (y > 0) {
            int n = y;
        } else {
            int n = -y;
            while (n > 0) {
                sum = sum - 1;
                n = n - 1;
            }
        }
        return sum;
    }
}
