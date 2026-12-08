public class FizzBuzz_Mutant4 {

    public static int fizzBuzz(int n) {
        int res = 0;
        if (n % 3 == 0) {
            res += 3;
        }
        return res;
    }
}
