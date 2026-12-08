public class Conjunction_Mutant4 {

    public static boolean conjunctOf(boolean b1, boolean b2) {
        if (b1 == false)
            return false;
        else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
