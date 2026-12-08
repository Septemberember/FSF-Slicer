import java.util.ArrayList;

public class TrafficController {

    public static int calculateFlow(int vehicles) {
        int MIN_VEHICLES = 10;
        int congestion = 0;
        if (vehicles < MIN_VEHICLES) {
            vehicles = MIN_VEHICLES;
            congestion = congestion - 3;
        }
        int flowRate = vehicles / 5 + 20;
        return flowRate + congestion;
    }
}
