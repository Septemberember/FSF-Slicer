/* 
 * DivisionOverflow_Mutant3
 */
 
public class DivisionOverflow_Mutant3 {
    // Prepare the inputs for division to simulate a simple edge case.
    public static int division_test_fail_overflow(int nom, int denom) {
        int tmp = (nom+1) / denom; // modifying nom by adding 1
        // Return the computed quotient for potential downstream validation.
        return tmp;
    }
}