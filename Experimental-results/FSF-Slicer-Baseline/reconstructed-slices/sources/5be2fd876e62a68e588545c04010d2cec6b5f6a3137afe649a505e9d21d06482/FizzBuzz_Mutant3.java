public class FizzBuzz_Mutant3 {

    public static int fizzBuzz(int n) {
        int res = 0;
        if (n % 2 == 0) {
            res += 3;
        }
        return res;
    }
}
