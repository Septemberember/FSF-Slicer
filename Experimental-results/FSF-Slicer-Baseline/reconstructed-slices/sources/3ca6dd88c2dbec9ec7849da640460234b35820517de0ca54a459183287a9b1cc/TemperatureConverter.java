public class TemperatureConverter {

    public static int convertTemperature(int celsius, int base) {
        int MIN_TEMP = 0;
        if ((celsius < MIN_TEMP)) {
            celsius = MIN_TEMP;
        } else {
        }
        int fahrenheit = (((celsius * 9) / 5) + 32);
        return fahrenheit;
    }
}
