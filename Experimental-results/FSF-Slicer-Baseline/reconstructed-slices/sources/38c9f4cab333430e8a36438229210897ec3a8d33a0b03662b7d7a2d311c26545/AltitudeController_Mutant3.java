public class AltitudeController_Mutant3 {

    public static int altitudeController(int currentHeight, int targetHeight) {
        int error = targetHeight - currentHeight;
        int absError = 0;
        absError = error < 0 ? -error : error + 10;
        int controlSignal = 0;
        if (absError > 30) {
        } else if (absError > 20) {
        } else if (absError > 10) {
        } else {
            controlSignal = error;
        }
        return controlSignal;
    }
}
