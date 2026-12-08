public class LeapYear_Original {

    public static boolean isLeapYear(int year) {
        boolean leap = false;
        if (year % 4 == 0) {
            if (year % 100 == 0) {
            } else
                leap = true;
        }
        return leap;
    }
}
