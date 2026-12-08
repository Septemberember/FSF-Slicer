public class WindCompensation_Mutant5 {

    public static int windCompensation(int windSpeed) {
        int compensation = 5;
        compensation += ((windSpeed - 20) * 2);
        return compensation;
    }
}
