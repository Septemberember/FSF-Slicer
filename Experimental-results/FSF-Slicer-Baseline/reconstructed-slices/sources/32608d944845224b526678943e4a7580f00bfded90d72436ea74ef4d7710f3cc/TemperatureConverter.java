public class TemperatureConverter {

    public static int convertTemperature(int celsius, int base) {
        int fahrenheit = celsius * 9 / 5 + 32;
        return fahrenheit;
    }
}
