public class WindCompensation_Mutant3 {

    public static int windCompensation(int windSpeed) {
        int compensation = 0;
        compensation = ((windSpeed - 20) * 2);
        return compensation;
    }
}
