public class AddHalfSelf_Mutant3 {

    public static int addHalfSelf(int x) {
        int n = x;
        int addNum = 0;
        if (x > 0) {
            n = -x;
        }
        while (n < 0) {
            if (n % 2 == 0) {
                addNum++;
            }
            n++;
        }
        if (x < 0) {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        } else {
            return x + addNum;
        }
    }
}
