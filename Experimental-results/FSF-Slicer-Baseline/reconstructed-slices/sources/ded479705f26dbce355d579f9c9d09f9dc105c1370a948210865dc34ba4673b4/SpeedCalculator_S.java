public class SpeedCalculator_S {

    public static int calculateSpeed(int time) {
        int MAX_TIME = 50;
        if (time > MAX_TIME) {
            time = MAX_TIME;
        }
        int speed = 100 - time * 2;
        return speed;
    }
}
