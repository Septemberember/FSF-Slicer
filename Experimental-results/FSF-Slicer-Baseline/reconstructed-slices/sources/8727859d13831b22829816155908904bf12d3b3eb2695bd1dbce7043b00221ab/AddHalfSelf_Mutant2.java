public class AddHalfSelf_Mutant2 {

    public static int addHalfSelf(int x) {
        int n = x;
        int addNum = 0;
        while (n > 0) {
            if (n % 2 == 1) {
                addNum++;
            }
            n--;
        }
        if (x < 0) {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        } else {
            return x + addNum;
        }
    }
}
