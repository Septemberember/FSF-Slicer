public class WindCompensation_Original {

    public static int windCompensation(int windSpeed) {
        int compensation = 0;
        if (windSpeed > 20) {
        } else if (windSpeed > 10) {
            compensation = windSpeed - 10;
        }
        return compensation;
    }
}
