public class AddHalfSelf_Mutant4 {

    public static int addHalfSelf(int x) {
        int n = x;
        int addNum = 0;
        n = -x;
        while ((n > 0)) {
            if (((n % 2) == 0)) {
                addNum += 2;
            }
            n--;
        }
        return (x - addNum);
    }
}
