public class LeapYear_Mutant1 {

    public static boolean isLeapYear(int year) {
        boolean leap = true;
        if (year % 4 == 0) {
            if (year % 100 == 0) {
            } else
                leap = true;
        }
        return leap;
    }
}
