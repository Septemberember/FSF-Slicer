public class SpeedCalculator_S {

    public static int calculateSpeed(int time) {
        int MAX_TIME = 50;
        int MIN_TIME = 5;
        if ((time < MIN_TIME)) {
            time = MIN_TIME;
        } else {
        }
        if ((time > MAX_TIME)) {
            time = MAX_TIME;
        }
        int speed = (100 - (time * 2));
        return speed;
    }
}
