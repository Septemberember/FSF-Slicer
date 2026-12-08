public class MulLoop_Mutant5 {

    public static int mulLoop(int a, int b) {
        int res = 0;
        for (int i = 0; (i < -b); i++) {
            res = (res - a);
        }
        return res;
    }
}
