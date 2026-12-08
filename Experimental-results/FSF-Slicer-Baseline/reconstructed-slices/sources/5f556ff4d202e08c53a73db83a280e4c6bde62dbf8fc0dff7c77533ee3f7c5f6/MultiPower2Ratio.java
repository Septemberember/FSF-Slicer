public class MultiPower2Ratio {

    public static int multiSumRatio(int x, int y) {
        int sum = x;
        int ratio = 0;
        if (y < 0) {
            y = -y;
        }
        if (y > 0) {
            int n = y;
            while (n > 0) {
                sum = sum + 1;
                n = n / 2;
            }
        } else {
            int n = -y;
        }
        int tmpFactor = 1;
        int multi = x * y;
        if (sum < 0) {
            sum = sum * -1;
        }
        sum = sum + tmpFactor;
        ratio = multi / sum;
        ratio = ratio * tmpFactor;
        return ratio;
    }
}
