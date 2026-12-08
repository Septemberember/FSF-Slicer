public class AddHalfSelf_Mutant1 {

    public static int addHalfSelf(int x) {
        int n = x;
        int addNum = 0;
        n = -x;
        while ((n > 0)) {
            if (((n % 2) == 0)) {
                addNum++;
            }
            n--;
        }
        return ((x - addNum) - 1);
    }
}
