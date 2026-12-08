public class WindCompensation_Mutant1 {

    public static int windCompensation(int windSpeed) {
        int compensation = 0;
        compensation = ((windSpeed - 20) * 3);
        return compensation;
    }
}
