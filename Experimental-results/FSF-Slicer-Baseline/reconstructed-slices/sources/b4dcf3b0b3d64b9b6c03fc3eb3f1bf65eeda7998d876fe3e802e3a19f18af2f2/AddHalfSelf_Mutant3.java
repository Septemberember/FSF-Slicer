public class AddHalfSelf_Mutant3 {

    public static int addHalfSelf(int x) {
        int n = x;
        int addNum = 0;
        while (n < 0) {
            if (n % 2 == 0) {
                addNum++;
            }
            n++;
        }
        if (x < 0) {
            return x - addNum;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
