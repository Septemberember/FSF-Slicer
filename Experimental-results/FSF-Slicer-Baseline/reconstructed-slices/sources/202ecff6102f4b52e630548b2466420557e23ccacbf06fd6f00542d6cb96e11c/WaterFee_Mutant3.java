public class WaterFee_Mutant3 {

    public static int calcWaterFee(int tons) {
        int n = tons;
        int fee = 0;
        while (n > 0) {
            if (n > 10) {
            } else if (n > 3) {
            } else {
                fee += 1;
            }
            n--;
        }
        return fee;
    }
}
