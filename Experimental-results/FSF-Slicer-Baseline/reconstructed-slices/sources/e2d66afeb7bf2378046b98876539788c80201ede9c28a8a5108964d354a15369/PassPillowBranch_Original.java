public class PassPillowBranch_Original {

    public static int passPillow(int n, int time) {
        time = (time % ((n - 1) * 2));
        return (((n * 2) - time) - 1);
    }
}
