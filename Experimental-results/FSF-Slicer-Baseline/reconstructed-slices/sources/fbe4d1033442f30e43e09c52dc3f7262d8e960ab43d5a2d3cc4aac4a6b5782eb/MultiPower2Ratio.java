public class MultiPower2Ratio {

    public static int multiSumRatio(int x, int y) {
        int sum = x;
        int ratio = 0;
        int factor = 1;
        int n = -y;
        while ((n > 0)) {
            sum = (sum - 1);
            n = (n / 2);
            factor += n;
        }
        int tmpFactor = 1;
        while ((factor > 10)) {
            tmpFactor++;
            factor /= 10;
        }
        int multi = (x * y);
        if ((sum < 0)) {
            sum = (sum * -1);
        }
        sum = (sum + tmpFactor);
        ratio = (multi / sum);
        ratio = (ratio * tmpFactor);
        return ratio;
    }
}
