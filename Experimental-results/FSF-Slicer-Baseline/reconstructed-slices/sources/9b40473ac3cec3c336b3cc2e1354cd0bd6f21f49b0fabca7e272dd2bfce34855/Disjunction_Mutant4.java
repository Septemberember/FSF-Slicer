public class Disjunction_Mutant4 {

    public static boolean disjunctOf(boolean b1, boolean b2) {
        if (b1 == true)
            return false;
        else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
