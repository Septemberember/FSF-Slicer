public class PassPillowBranch_Mutant4 {

    public static int passPillow(int n, int time) {
        time = time % ((n - 1) * 3);
        if (time < n) {
            return time + 1;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
