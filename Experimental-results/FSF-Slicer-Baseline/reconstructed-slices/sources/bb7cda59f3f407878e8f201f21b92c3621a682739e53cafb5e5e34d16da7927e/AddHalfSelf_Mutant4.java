public class AddHalfSelf_Mutant4 {

    public static int addHalfSelf(int x) {
        int n = x;
        int addNum = 0;
        if (x < 0) {
            n = -x;
        }
        while (n > 0) {
            if (n % 2 == 0) {
                addNum += 2;
            }
            n--;
        }
        if (x < 0) {
            return x - addNum;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
