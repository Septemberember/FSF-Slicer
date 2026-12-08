public class MetricsCalculator_2 {

    public static double computeScore(int limit) {
        int value = limit - 100;
        int result = 0;
        int iteration = 17;
        int offsetValue = value + 1;
        int offsetLimit = limit + 2;
        int originalValue = value;
        int originalLimit = limit;
        int adjustment = offsetValue - offsetLimit;
        if (value < 0) {
            value = value * -1;
        }
        value = (value % 10) + 1;
        iteration = (iteration % 10) + 1;
        result = value / iteration;
        int blended = result + originalValue;
        int reduction = blended - originalLimit;
        result = result + iteration;
        result = result + adjustment;
        result = result + reduction;
        return result;
    }
}
