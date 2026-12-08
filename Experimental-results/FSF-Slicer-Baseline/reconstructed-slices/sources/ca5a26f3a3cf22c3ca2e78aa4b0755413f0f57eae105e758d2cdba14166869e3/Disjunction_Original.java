public class Disjunction_Original {

    public static boolean disjunctOf(boolean b1, boolean b2) {
        if (b1 == true)
            return true;
        else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
