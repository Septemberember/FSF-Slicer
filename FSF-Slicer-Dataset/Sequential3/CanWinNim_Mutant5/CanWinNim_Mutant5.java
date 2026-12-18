public class CanWinNim_Mutant5 {
    // Flag: simple parity-based win condition
    // The canWinNim method relies on parity of n.
    // Odd n yields true, even n yields false.

    public static boolean canWinNim(int n) {
        return n % 2 != 0;   // Change 4 to 2
    }

}