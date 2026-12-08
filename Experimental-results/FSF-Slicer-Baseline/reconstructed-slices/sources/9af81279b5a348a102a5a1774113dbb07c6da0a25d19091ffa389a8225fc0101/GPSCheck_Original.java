public class GPSCheck_Original {

    public static int GPSCheck(int satellites, int signalStrength) {
        int alarm = 0;
        if (signalStrength < 20) {
            alarm = 2;
        }
        return alarm;
    }
}
