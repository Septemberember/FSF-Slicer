public class Conjunction_Mutant1 {

    public static boolean conjunctOf(boolean b1, boolean b2) {
        if (b1 == true)
            return false;
        else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
