Feature: LoginFlow
  Generated login flow used for golden tests.

  Scenario Outline: User can log in with valid credentials
    Given the app is launched
    When I enter "<user_field>" into "user_field"
    And I enter the value of MOBISCOUT_LOGIN_PASSWORD into "password_field"
    And I enter the one-time code from MOBISCOUT_OTP_SECRET into "otp_field"
    And I tap "login_btn"
    And I wait 3 seconds
    And I swipe up
    And I press back
    Then "Welcome" is visible

    Examples:
      | user_field |
      | alice@example.com |

