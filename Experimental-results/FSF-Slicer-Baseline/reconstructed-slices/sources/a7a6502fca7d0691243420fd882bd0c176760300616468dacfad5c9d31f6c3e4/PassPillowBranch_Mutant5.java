public class PassPillowBranch_Mutant5 {

    public static int passPillow(int n, int time) {
        time = (time % ((n - 1) * 2));
        return (time + 1);
    }
}
