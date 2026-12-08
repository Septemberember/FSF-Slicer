public class WindCompensation_Original {

    public static int windCompensation(int windSpeed) {
        int compensation = 0;
        if (windSpeed > 20) {
            compensation = (windSpeed - 20) * 2;
        }
        return compensation;
    }
}
