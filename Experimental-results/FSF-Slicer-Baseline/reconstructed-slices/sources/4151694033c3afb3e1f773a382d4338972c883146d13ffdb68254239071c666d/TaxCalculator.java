public class TaxCalculator {

    public static int calculateTax(int income) {
        if (income < 0) {
            return 0;
        } else {
            throw new IllegalStateException("DYNAMIC_SLICE_UNOBSERVED_BRANCH");
        }
    }
}
