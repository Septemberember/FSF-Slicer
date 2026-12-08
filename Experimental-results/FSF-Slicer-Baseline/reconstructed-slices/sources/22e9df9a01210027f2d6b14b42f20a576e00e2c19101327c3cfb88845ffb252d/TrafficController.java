import java.util.ArrayList;

public class TrafficController {

    public static int calculateFlow(int vehicles) {
        int MAX_VEHICLES = 200;
        int MIN_VEHICLES = 10;
        int congestion = 0;
        if ((vehicles < MIN_VEHICLES)) {
            vehicles = MIN_VEHICLES;
            congestion = (congestion - 3);
        } else {
            congestion = (congestion + 1);
        }
        if ((vehicles > MAX_VEHICLES)) {
            vehicles = MAX_VEHICLES;
            congestion = (congestion * 2);
        }
        int flowRate = ((vehicles / 5) + 20);
        return (flowRate + congestion);
    }
}
